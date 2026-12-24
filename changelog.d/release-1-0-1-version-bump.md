---
type: change
scope: release
---
### Changed

- 版號 `1.0.0` → `1.0.1`（PATCH，repo owner 於 2026-12-24 核可）：同步 `VERSION`、`pyproject.toml`、兩處 `__version__`、`scripts/build_release_artifact.py` 的 manifest 預設值與斷言真實版號的測試。
- **不相容變更**：本版移除 `hippo syncback` 與 7 個一次性 `hippo knowledge` 指令（見 Removed）。仍需要時可從 commit `f1aac0d` 取回。
- 1.0.1 的 16 個 release gate 從 pending 起算；tag 標示 candidate，不代表已通過 gate。
