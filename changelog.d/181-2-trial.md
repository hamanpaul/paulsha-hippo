新增 opt-in 中文衍生索引快照與離線分路排名；既有搜尋入口維持原行為。
修正快照沿用共用 CJK 編譯器，並提供 connection 查詢及加權/未加權路由排名。
新增直接從合成 Markdown 原子建置隔離索引的 opt-in `cjk_experiment` 路徑，不發布 live retrieval.db。
降級時改從同一快照的原詞表執行 A-prime，不跨讀 live 索引。
統一降級原詞排名 helper，確保連線、快照路徑、舊 schema 與 boost modes 的排序一致。
