---
type: change
---
- 切成 2–3 批蒸餾的 session，每批附上其他批的內容供對照，避免把後來撤回或更正的裁決寫成現行做法。只有宣告 `provider_context` 達 131072 的 profile 會收到（出貨設定為 claude），4 批以上、prompt 超過 96 KiB 或備援模型維持原本的 prompt。既有部署要在設定檔的 claude profile 加上 `provider_context: 200000` 才會生效。
