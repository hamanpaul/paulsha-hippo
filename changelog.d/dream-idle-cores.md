---
type: change
---
- `hippo dream run` 新增 `--max-load-per-core`：忙碌門檻取 `max(--max-load, 係數 × 核心數)`。排程 service 與 `dream supervise` 預設帶 0.75；`--max-load` 預設仍為 4.0，supervise 明確指定 `--max-load` 時以指定值為準。門檻經縮放時，忙碌跳過的 JSON 會附上 `max_load`。既有安裝需重跑 `hippo install service` 才會套用。
- 整句只有招呼、連線測試或「繼續」的 prompt 不再自動注入 shortlist；`hippo recall` 不受影響。這會縮小 offered 分母，屬口徑變化，不是採用率提升。
