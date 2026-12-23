# stage2-knowledge-retitle Specification

## Purpose
為缺少有效標題的知識切片產生可搜尋的標題與檔名，保留原有識別碼、內容及稽核紀錄，並排除文件碎片。規範試跑、套用與模型離線時的處理方式。

## Requirements
### Requirement: slugify 保留 CJK 文字

`slugify(title)` SHALL 保留 Unicode 文字字元（含 CJK）與數字，僅將標點、空白與符號折成 `-`，使純 CJK 標題產生非空、可讀的 slug；title 去除非文字字元後為空時，SHALL fallback 為 `untitled`。此變更 MUST NOT 改變既有 ASCII 標題的 slug 結果。

#### Scenario: 純 CJK 標題產生 CJK slug

- **WHEN** `slugify("動工前")`
- **THEN** 回傳值 SHALL 為非空且保留 CJK（非 `untitled`）

#### Scenario: ASCII 標題 slug 不變

- **WHEN** `slugify("CI gating note")`
- **THEN** 回傳值 SHALL 為 `ci-gating-note`（與既有行為一致）

#### Scenario: 空/純標點標題仍 fallback

- **WHEN** `slugify("---")` 或 `slugify("")`
- **THEN** 回傳值 SHALL 為 `untitled`

