新增保守的 outcome binding 提案判定；一般歷史來源最高 partial，只有完整注入式合成驗證鏈可標示 synthetic bound，決策維持 no-op。

- 驗證安全投影摘要與合成證據版本／proof；無 verifier 時正式來源維持弱關聯。

- 修正合成證據的時間衝突優先序、嚴格整數版本及空白識別值檢查，並限制候選數輸出；補齊缺件與歧義反例。

修正採用證據的時序檢查：有提供的時間即獨立檢查，矛盾與明確驗證失敗一律 unbound。
Fail closed when a returned and verified timestamp are equal even if the applied timestamp is omitted.
