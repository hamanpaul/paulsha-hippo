新增 outcome 專用 SQLite 交易 ledger、摘要綁定的 import/replay 與唯讀 show CLI，支援冪等重送、衝突失效及隔離原因查詢。

補件支援排序去重的多項弱證據重評，待決多層前件須逐層明確重播才會生效。

補件欄位衝突現明確降為 unbound，所有補件摘要均納入 binding identity；修正跨 repo effective 查詢，並補上 ledger 隔離與關係反例。

修正鏈式待決的向後阻擋及前件衝突檢查，並補上逐步重播、跨 repo 與 fork 排列反例。

加入鎖定 producer 合成匯出原始 bytes 的 CLI 匯入與完整重送契約測試。
Propagate lineage conflicts through already-pending ancestors and clear candidate details from unbound conflicting-supplement proposals.
