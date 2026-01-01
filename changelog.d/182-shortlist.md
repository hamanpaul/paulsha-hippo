---
type: feat
---
- #182（第 1 項）新增有界短清單純組包與受控旗標（R1、R2）：
  - `runtime_flags.HygieneFlags` 與 `load_flags` 新增 `shortlist.bounded_delivery` 布林旗標（預設 `false`，壞型別退回 `false`），旗標關閉時既有 `format_shortlist` 與 `build_shortlist_and_record` 維持逐位元一致。
  - `retrieval` 新增 `pack_shortlist`、`pack_shortlist_detailed`、`encode_claude_envelope`、`encode_copilot_envelope`、`effective_wire_limit`、`fd_pipe_buf`、`assess_candidate_content` 與安全檢查（`is_valid_slice_id`、`is_safe_locator`），依單列 896 UTF-8 bytes、整包 3,072 bytes 與 `min(4,096, PIPE_BUF)` wire 上限逐列加入並於遮蔽與 JSON 跳脫後重算；禁止剪斷否定詞或杜撰限制，結構不明、衝突、否定限制無法保留或超額時退回「需詳細讀取」，仍超額則整列移除，必要提示放不下或遮蔽器失效則整包空回。
  - `hooks/_shortlist_common` 新增安全來源讀取（`read_safe_source`）與唯讀固定前 3 筆不補位組包入口（`pack_bounded_shortlist`），不改動既有 ledger 與實機發送路徑。
  - `tests/test_retrieval.py` 與 `tests/test_runtime_flags.py` 補齊 `test_wire_budget_after_redaction` 反例、雙 envelope 序列化、`PIPE_BUF` 邊界、安全來源與附 SHA-256 雜湊的固定離線對照組包 fixture。
