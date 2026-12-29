---
type: fix
---
- `contrib/local-harness` 的 `agy-headless`：不再使用 `--mode plan`（agy 可能改回待核可的計畫，而不是要求的輸出），去除回覆外層的 Markdown fence，預設模型改為 `gemini-4-neon-high`（agy 已不接受原本的 `gemini-3.6-flash-high`）。
- 檔頭與 README 註明 agy 不在預設 atomization 名單的原因，以及 `--sandbox` 不會蓋過寬鬆的 `permissions.allow`。
