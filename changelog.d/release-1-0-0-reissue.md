---
type: change
scope: release
---
### Changed

- 1.0.0 重新定版：repo owner 於 2026-12-24 決定移除從未發布 GitHub Release 的 `v1.0.0`（`f75ffa1a`）與 `v1.0.1`（`3837db1d`）tag，兩者的內容併入 1.0.0。16 個 release gate 全數通過後，才在受測的 candidate commit 打 `v1.0.0` 並發布。
- **不相容變更**：移除 `hippo syncback` 與 7 個一次性 `hippo knowledge` 指令（見 Removed）。仍需要時可從 commit `f1aac0d` 取回。
