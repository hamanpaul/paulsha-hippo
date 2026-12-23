# SkillOpt atomize layer

`paulshaclaw.memory.skillopt` 是 Stage 2 的離線最佳化模組，用來精煉
`paulshaclaw/memory/atomizer/skills/atomize-knowledge-slice.md`。

## Guardrails

- **Gate-protected**：只有候選 skill 在 validation set 上嚴格優於 baseline 才會覆寫；最壞情況是 skill 保持不變。
- **Fail-closed**：rollout、optimizer、judge 任一模型失敗都不會留下半套結果；skill 維持原樣。
- **不接 dream**：由獨立的每週 timer 或人工執行。
- **有界成本**：每輪只抽 `val_sample`＋`train_sample` 筆（各 project 輪流、每週換一批），呼叫數約 `val×4 + train + 1`，預設 57 次；單次失敗重試一次。
- **不獎勵多寫**：評審看得到原文；沒有可重用知識時，不產生 slice 才是滿分，把樣板或 agent 指令寫成筆記要扣分。
- **雜訊門檻**：平均分數要進步超過 `min_gain` 才改寫。
- **改寫位置**：結果寫到 `~/.config/paulsha-hippo/skills/`，出貨版不動；舊版備份在同處的 `skillopt-history/`。出貨版更新後，改寫版自動失效，等下次重新最佳化。要手動還原，刪掉該目錄下的 `atomize-knowledge-slice.md` 即可。
- **Judge scope**：LLM judge 只評原子化品質（顆粒度、概念邊界、one-concept-per-slice、relations、沒看過 session 能否讀懂、是否可重用、是否忠於來源且沒漏掉可重用知識），**不**負責 project 判定；project 仍由 importer / `project_resolver` 決定。
- **Reference-only notes**：`~/notes` 只作 judge rubric，唯讀、不是 gold，也不會被寫入；`PersonalVault` 會被排除。

## Model roles

- **rollout**: atomizer `LLMPromoter`，透過 canonical router 執行 `atomization` task class
- **optimizer**: 透過 canonical router 執行 `skillopt` task class
- **judge**: 透過 canonical router 執行 `skillopt` task class

## External CLI profiles

- **共用設定源**：`external_agents.profiles` 宣告 tier、traits、task class、model、effort 與 tokenized argv。
- **身份邊界**：SkillOpt rollout、`hippo atomize --promoter llm` 與 importer title 生成共用同一組外部 headless CLI router；OAuth/API key、endpoint 與 launcher lifecycle 不屬於 Hippo。
- **judge / optimizer**：只選 `task_classes` 含 `skillopt` 的 canonical profiles；prompt 只走 stdin，且不繼承 parent environment。`skillopt.yaml` 的 legacy `judge_command` 已退休並會 fail closed。

### 替換 backend 步驟

1. 在 canonical `external_agents.profiles` 新增或調整一個外部 CLI profile。
2. 以 tokenized argv 指定模型與 effort；禁止 shell wrapper、prompt argv 與權限繞過旗標。
3. 重新跑 `hippo atomize ...` 或 `hippo skillopt run ...`，查看 bounded fallback/provenance。

## CLI

```bash
hippo skillopt run --dry-run
hippo skillopt run --budget 1
hippo install service --skillopt-weekly   # 每週日 04:30 自動執行
```

可選設定檔：`~/.agents/config/skillopt.yaml`

```yaml
alpha: 0.4
val_ratio: 0.2
min_project_sample: 2
judge_timeout: 600
val_sample: 12
train_sample: 8
reference_sample: 3
min_gain: 0.05
```

若目前沒有 validation items，CLI 會明確提醒先跑 importer；若 inbox 已存在，也會提示目前 split 設定可能讓資料全部留在 train。
